package com.example.crabit_watch_app

/** Validate the same ROM geometry as the desktop one-shot status-clear gate. */
internal fun isStatusClearRomProfile(raw: ByteArray): Boolean {
    fun u8(i: Int) = raw[i].toInt() and 0xff
    fun u16(i: Int) = u8(i) or (u8(i + 1) shl 8)
    if (raw.size < 27 || u8(0) != 18 || u8(1) != 1 ||
        u8(7) != 64 || u16(8) != 0x0483 || u16(10) != 0xdf11 ||
        u16(12) != 0x2200 || u8(17) != 1 ||
        u8(18) != 9 || u8(19) != 2 || u8(22) != 1 || u8(23) != 1
    ) return false
    val end = 18 + u16(20)
    if (end != raw.size) return false
    var internalSeen = false
    var inInternal = false
    var functionalSeen = false
    var cursor = 27
    while (cursor < end) {
        if (end - cursor < 2) return false
        val length = u8(cursor)
        if (length < 2 || length > end - cursor) return false
        when (u8(cursor + 1)) {
            4 -> {
                if (length != 9 || u8(cursor + 2) != 0) return false
                inInternal = u8(cursor + 3) == 0
                if (inInternal) {
                    if (internalSeen || u8(cursor + 4) != 0 || u8(cursor + 5) != 0xfe ||
                        u8(cursor + 6) != 1 || u8(cursor + 7) != 2
                    ) return false
                    internalSeen = true
                }
            }
            0x21 -> {
                // This functional descriptor applies to the entire DFU
                // interface, regardless of where it follows the alternates.
                if (!internalSeen || functionalSeen || length != 9 ||
                    (u8(cursor + 2) and 0x03) != 0x03 ||
                    (u8(cursor + 2) and 0xf0) != 0 ||
                    u16(cursor + 3) != 255 || u16(cursor + 5) != 2048 ||
                    u16(cursor + 7) != 0x011a
                ) return false
                functionalSeen = true
            }
            else -> return false
        }
        cursor += length
    }
    return internalSeen && functionalSeen
}

/** At most one clear, only during the just-entered session. Never clears from inspection. */
internal class DfuRomPrepare(
    private val transport: DfuControlTransport,
    private val validateProfile: () -> Unit,
) {
    private var started = false

    fun execute(): Boolean {
        check(!started) { "DFU ROM preparation is one-shot" }
        started = true
        var clearedToIdle = false
        requireDfuIdle(transport, 0, observeError = true) { status ->
            if (!status.contentEquals(byteArrayOf(10, 0, 0, 0, 10, 0))) {
                false
            } else {
                validateProfile()
                val alternate = ByteArray(1)
                val selected = transport.controlTransfer(
                    0x81, 0x0a, 0, 0, alternate, alternate.size, DfuProtocol.CONTROL_TIMEOUT_MS,
                )
                if (selected != 1 || alternate[0] != 0.toByte()) {
                    throw DfuFailure("dfu_profile", "无法确认 ROM DFU 当前使用内部 Flash 接口，未清除状态")
                }
                val cleared = transport.controlTransfer(
                    DfuProtocol.BM_CLASS_OUT, 0x04, 0, 0, ByteArray(0), 0,
                    DfuProtocol.CONTROL_TIMEOUT_MS,
                )
                if (cleared != 0) {
                    throw DfuFailure("dfu_clear", "状态清除未获确认，已停止，不重试")
                }
                requireDfuIdle(transport, 0, observeError = false)
                clearedToIdle = true
                true
            }
        }
        return clearedToIdle
    }
}

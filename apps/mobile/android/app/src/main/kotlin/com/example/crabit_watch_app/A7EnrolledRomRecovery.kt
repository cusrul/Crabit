package com.example.crabit_watch_app

/** Debug bench enrollment, not a general-purpose ROM writer or layout migration. */
internal object A7EnrolledRomRecovery {
    const val SERIAL = "208F398D4834"
    const val TAG = "local-0.3.0-local.83da4d17"
    const val MANIFEST = "c13d52f04517715c8338c2ba6a0db6136b39f483f04d53778fae2e2dbdc88be9"
    private const val RESIDENT = "a8a3c7256733754da40988a33de9cb637c7007fafb1124462d468e8e20c79109"
    private const val IDENTITY = "23a9d307608e451c5cca9f83dc6471a1ed7ce835fa37038dbb68bb7b9b9610d7"

    fun requireEnrollment(serial: String, tag: String, manifest: String) {
        if (serial != SERIAL || tag != TAG || manifest != MANIFEST) {
            throw DfuFailure("rom_not_enrolled", "ROM 恢复只接受已登记的手表和固件清单")
        }
    }

    /** USB profile, active alt and attachment continuity must be checked by the caller. */
    fun prove(serial: String, tag: String, manifest: String, read: (Int, Int) -> ByteArray) {
        requireEnrollment(serial, tag, manifest)
        verify(A7Layout.BASE, A7Layout.COMMIT - A7Layout.BASE, RESIDENT, "resident", read)
        verify(A7Layout.IDENTITY, A7Layout.PAGE_BYTES, IDENTITY, "identity", read)
    }

    private fun verify(
        address: Int, bytes: Int, expected: String, region: String, read: (Int, Int) -> ByteArray,
    ) {
        val actual = read(address, bytes)
        val digest = a7Sha256(actual)
        if (actual.size != bytes || digest != expected) {
            throw DfuFailure(
                "rom_layout_mismatch",
                "ROM $region 与登记值不符（${actual.size} 字节，SHA-256 $digest）",
            )
        }
    }
}

/** Explicit state-5 cleanup, never CLRSTATUS and never part of an automatic plan. */
internal fun abortEnrolledRomDownload(
    wire: DfuControlTransport,
    iface: Int,
    requireSession: () -> Unit,
    onDispatch: () -> Unit,
) {
    fun state(): Int {
        requireSession()
        val bytes = ByteArray(1)
        val received = wire.controlTransfer(
            DfuProtocol.BM_CLASS_IN, DfuProtocol.DFU_GETSTATE, 0, iface, bytes, 1,
            DfuProtocol.CONTROL_TIMEOUT_MS,
        )
        requireSession()
        if (received != 1) throw DfuFailure("abort_state", "未读到有效 DFU 状态")
        return bytes[0].toInt() and 0xff
    }

    val before = state()
    if (before != DfuProtocol.DFU_DNLOAD_IDLE) {
        throw DfuFailure("abort_state", "仅允许在状态 5 发送 ABORT；当前状态 $before，未发送")
    }
    requireSession()
    onDispatch()
    val result = wire.controlTransfer(
        DfuProtocol.BM_CLASS_OUT, 0x06, 0, iface, ByteArray(0), 0, DfuProtocol.CONTROL_TIMEOUT_MS,
    )
    if (result != 0) throw DfuFailure("abort_failed", "单次 ABORT 未获确认，不重发")
    val after = state()
    if (after != DfuProtocol.DFU_IDLE) {
        throw DfuFailure("abort_failed", "单次 ABORT 后状态 $after，不重发")
    }
}

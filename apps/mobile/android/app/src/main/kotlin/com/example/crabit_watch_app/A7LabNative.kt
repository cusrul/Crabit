package com.example.crabit_watch_app

internal object A7LabNative {
    val available = try {
        System.loadLibrary("crabit_a7_dfu_lab")
        true
    } catch (_: LinkageError) {
        false
    } catch (_: SecurityException) {
        false
    }

    external fun getStatus(fd: Int, data: ByteArray, timeout: Int): Int
}

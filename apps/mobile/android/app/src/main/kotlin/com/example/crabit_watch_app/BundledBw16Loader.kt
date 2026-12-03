package com.example.crabit_watch_app

import java.io.InputStream

internal const val BW16_LOADER_ASSET = "bw16/ram_loader.bin"

internal fun readBundledBw16Loader(
    open: () -> InputStream,
    spec: Bw16LoaderSpec = PINNED_BW16_LOADER,
): ByteArray {
    val bytes = try {
        open().use { input ->
            val buffer = ByteArray(spec.length + 1)
            var count = 0
            while (count < buffer.size) {
                val read = input.read(buffer, count, buffer.size - count)
                if (read < 0) break
                if (read == 0) throw IllegalStateException("Loader stream did not advance")
                count += read
            }
            buffer.copyOf(count)
        }
    } catch (_: Exception) {
        throw Bw16Failure(
            "bundled_loader_missing",
            "App 缺少内置烧录组件，请安装包含该组件的版本；尚未写入",
            Bw16Outcomes(),
        )
    }
    if (!bw16LoaderMatches(bytes, spec)) {
        throw Bw16Failure(
            "bundled_loader_invalid",
            "App 内置烧录组件校验失败，请重新安装正确版本；尚未写入",
            Bw16Outcomes(),
        )
    }
    return bytes
}

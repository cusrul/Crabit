package com.example.crabit_watch_app

import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class AndroidWorkshopReleaseTest {
    private val tag = "local-0.3.0-test"
    private val manifest = "{}".toByteArray()
    private val files = linkedMapOf(
        "manifest.json" to manifest,
        "stm32-app.elf" to ByteArray(0),
        "bw16-main.bin" to ByteArray(0),
        "bw16-extension.bin" to ByteArray(0),
        "bw16-report.json" to ByteArray(0),
        "bw16-inputs.json" to ByteArray(0),
    )

    @Test
    fun `rejects a corrupted manifest digest before parsing any JSON`() {
        reject("清单摘要不符", files, sha = "0".repeat(64))
    }

    @Test
    fun `rejects both recovery assets and non-flat paths`() {
        for (name in listOf("stm32-full.elf", "release/manifest.json", "../manifest.json")) {
            reject("未允许的文件", files + (name to ByteArray(0)))
        }
    }

    @Test
    fun `rejects an incomplete bundle and an oversized decompressed manifest`() {
        reject("全部五个产物", files - "bw16-inputs.json")
        reject("超过大小上限", files + ("manifest.json" to ByteArray(64 * 1024 + 1)))
    }

    @Test
    fun `rejects a nonlocal tag before opening the ZIP`() {
        val failure = assertThrows(IllegalArgumentException::class.java) {
            AndroidWorkshopRelease.load(ByteArray(0).inputStream(), "0.3.0-test", a7Sha256(manifest))
        }
        assertTrue(failure.message.orEmpty().contains("本地 release tag"))
    }

    private fun reject(expected: String, entries: Map<String, ByteArray>, sha: String = a7Sha256(manifest)) {
        val bytes = ByteArrayOutputStream()
        ZipOutputStream(bytes).use { zip ->
            for ((name, data) in entries) {
                zip.putNextEntry(ZipEntry(name))
                zip.write(data)
                zip.closeEntry()
            }
        }
        val failure = assertThrows(RuntimeException::class.java) {
            AndroidWorkshopRelease.load(bytes.toByteArray().inputStream(), tag, sha)
        }
        assertTrue(failure.message.orEmpty(), failure.message.orEmpty().contains(expected))
    }
}

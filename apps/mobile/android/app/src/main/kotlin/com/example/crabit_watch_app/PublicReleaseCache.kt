package com.example.crabit_watch_app

import java.io.File
import java.io.InputStream

internal fun InputStream.readPublicReleaseBytes(limit: Int): ByteArray {
    val bytes = readNBytesCompat(limit + 1)
    require(bytes.isNotEmpty() && bytes.size <= limit) { "公开固件文件大小无效" }
    return bytes
}

private fun InputStream.readNBytesCompat(count: Int): ByteArray {
    val output = java.io.ByteArrayOutputStream()
    val buffer = ByteArray(8192)
    while (output.size() < count) {
        check(!Thread.currentThread().isInterrupted) { "文件读取已取消" }
        val read = read(buffer, 0, minOf(buffer.size, count - output.size()))
        if (read < 0) break
        output.write(buffer, 0, read)
    }
    return output.toByteArray()
}

internal class PublicReleaseCache(cacheDir: File) {
    private val folder = File(cacheDir.canonicalFile, "public-firmware-cache/latest")

    fun read(name: String, limit: Int): ByteArray {
        require(folder.canonicalFile == folder && folder.isDirectory) { "公开固件缓存不可用，请重新下载" }
        val file = File(folder, name)
        require(file.canonicalFile == file && file.isFile) { "缺少公开固件文件：$name" }
        return file.inputStream().use { it.readPublicReleaseBytes(limit) }
    }
}

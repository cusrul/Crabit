package com.example.crabit_watch_app

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.util.zip.ZipInputStream
import org.json.JSONObject

/** Immutable staging snapshot for the Android OTG writer. */
internal class AndroidWorkshopRelease private constructor(
    val publicRelease: Boolean,
    val tag: String,
    val manifestSha256: String,
    val buildId: String,
    private val app: ByteArray,
    val appPin: A7AppPin,
    val pairPin: Bw16PairPin,
    private val main: ByteArray,
    private val extension: ByteArray,
    private val evidence: Bw16PairEvidence,
) {
    fun appPayload() = app.copyOf()
    fun needsPairWrite(verifiedPairMatches: Boolean) = publicRelease || !verifiedPairMatches

    fun requireRomRecoverySource() {
        if (publicRelease) throw DfuFailure("unsupported_source", "公开固件不支持 ROM 恢复")
    }

    fun preparePair() = Bw16PairTransaction(
        main, extension, pairPin, evidence, baud = BW16_FAST_BAUD,
    ).apply { prepare() }

    companion object {
        private val names = mapOf(
            "manifest.json" to 64 * 1024,
            "stm32-app.elf" to 16 * 1024 * 1024,
            "bw16-main.bin" to Bw16PairLayout.MAIN_MAX,
            "bw16-extension.bin" to Bw16PairLayout.EXT_MAX,
            "bw16-report.json" to 256 * 1024,
            "bw16-inputs.json" to 1024 * 1024,
        )
        private val fileForRole = mapOf(
            "app" to "stm32-app.elf", "bw16-main" to "bw16-main.bin",
            "bw16-extension" to "bw16-extension.bin", "bw16-report" to "bw16-report.json",
            "bw16-inputs" to "bw16-inputs.json",
        )
        private val shaPattern = Regex("[0-9a-f]{64}")
        private val tagPattern = Regex("local-[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,121}")

        fun load(input: InputStream, tag: String, manifestSha256: String): AndroidWorkshopRelease {
            require(tagPattern.matches(tag) && shaPattern.matches(manifestSha256)) {
                "需要明确的本地 release tag 和可信清单 SHA-256"
            }
            val entries = linkedMapOf<String, ByteArray>()
            ZipInputStream(input).use { zip ->
                while (true) {
                    val entry = zip.nextEntry ?: break
                    val cap = names[entry.name] ?: error("压缩包包含未允许的文件")
                    require(!entry.isDirectory && entry.name !in entries) { "压缩包内文件名重复或无效" }
                    val bytes = ByteArrayOutputStream()
                    val buffer = ByteArray(8192)
                    while (true) {
                        check(!Thread.currentThread().isInterrupted) { "文件读取已取消" }
                        val read = zip.read(buffer)
                        if (read < 0) break
                        require(bytes.size() + read <= cap) { "${entry.name} 超过大小上限" }
                        bytes.write(buffer, 0, read)
                    }
                    entries[entry.name] = bytes.toByteArray()
                }
            }
            require(entries.keys == names.keys) { "本地 release 必须包含清单和全部五个产物" }
            return validate(entries, tag, manifestSha256, false)
        }

        fun loadPublic(
            tag: String, manifestSha256: String, trustedKey: ByteArray,
            read: (String, Int) -> ByteArray,
        ): AndroidWorkshopRelease {
            require(shaPattern.matches(manifestSha256)) { "需要明确的清单 SHA-256" }
            val manifest = read("manifest.json", names.getValue("manifest.json"))
            val signature = read("manifest.sig", 72)
            require(PublicManifestSignature.verify(manifest, signature, trustedKey) &&
                a7Sha256(manifest) == manifestSha256) { "公开固件清单验签失败或摘要不符" }
            val entries = names.mapValues { (name, cap) ->
                if (name == "manifest.json") manifest else read(name, cap)
            }
            return validate(entries, tag, manifestSha256, true)
        }

        private fun validate(
            entries: Map<String, ByteArray>, tag: String, manifestSha256: String, publicRelease: Boolean,
        ): AndroidWorkshopRelease {
            fun entry(name: String) = entries.getValue(name)
            val manifestBytes = entry("manifest.json")
            require(a7Sha256(manifestBytes) == manifestSha256) { "release 清单摘要不符" }
            fun json(name: String) = JSONObject(entry(name).toString(Charsets.UTF_8).removePrefix("\uFEFF"))
            val manifest = json("manifest.json")
            val version = manifest.getString("version")
            require((if (publicRelease) version.matches(Regex("[0-9A-Za-z][0-9A-Za-z._+-]{0,63}")) &&
                tag == "v$version" else tag == "local-$version") &&
                manifest.integer("schema") == 1L && manifest.getString("flash_scheme") == "a7" &&
                manifest.getString("layout") == "stm32-a7-three-page-v3" && manifest.integer("layout_id") == 3L
            ) { "此 release 不是指定的 A7 布局 3 增量包；不支持整片恢复" }
            require(manifest.getJSONObject("bw16").getString("flashloader_sha256") ==
                PINNED_BW16_LOADER.sha256) { "release 固定的 RAM loader 不受支持" }
            val assets = manifest.getJSONArray("artifacts")
            require(if (publicRelease) assets.length() in fileForRole.size..64
                else assets.length() == fileForRole.size) { "release 产物数量无效" }
            val byRole = linkedMapOf<String, JSONObject>()
            val filenames = mutableSetOf("manifest.json", "manifest.sig")
            for (i in 0 until assets.length()) {
                val asset = assets.getJSONObject(i)
                val role = asset.getString("role")
                val name = asset.getString("file")
                require(filenames.add(name)) { "release 文件名重复" }
                val expectedName = fileForRole[role]
                if (expectedName == null) {
                    require(publicRelease && role in setOf("full", "preview") && name !in names) {
                        "不支持的 release 产物角色"
                    }
                    continue
                }
                require(byRole.put(role, asset) == null && name == expectedName)
                require(asset.getString("target") == if (role == "app") "stm32-watch-a7" else "bw16-experience")
                val data = entry(name)
                require(asset.integer("bytes") == data.size.toLong() && asset.getString("sha256") == a7Sha256(data)) {
                    "$name 与清单的大小或 SHA-256 不符"
                }
            }
            require(byRole.keys == fileForRole.keys) { "release 缺少必需产物" }
            val appAsset = byRole.getValue("app")
            val appWrite = appAsset.getJSONObject("write")
            require(appAsset.getJSONObject("compat").integer("layout_id") == 3L &&
                appWrite.getString("scheme") == "a7" && appWrite.stringSet("writes") == setOf("app", "commit") &&
                appWrite.stringSet("preserves") == setOf("boot", "identity", "kv", "settings", "store"))
            val pairId = byRole.getValue("bw16-main").getString("pair")
            require(pairId.isNotBlank() && byRole.filterKeys { it.startsWith("bw16-") }
                .values.all { it.getString("pair") == pairId }) { "BW16 产物不是同一配对" }
            for ((role, address, length) in listOf(
                Triple("bw16-main", "0x08006000", Bw16PairLayout.MAIN_MAX),
                Triple("bw16-extension", "0x08107000", Bw16PairLayout.EXT_MAX),
            )) {
                val write = byRole.getValue(role).getJSONObject("write")
                require(write.getString("scheme") == "bw16-pair" && write.getString("address") == address &&
                    write.integer("length") == length.toLong())
            }
            val build = appAsset.getString("build_id")
            val app = extractA7ReleasePayload(entry("stm32-app.elf"), appAsset.getString("sha256"), build)
            val report = json("bw16-report.json")
            val pairPin = Bw16PairPin(
                byRole.getValue("bw16-main").getString("sha256"),
                byRole.getValue("bw16-extension").getString("sha256"),
            )
            val evidence = Bw16PairEvidence(
                report.getString("status"), report.integer("main_bytes"), report.integer("extension_bytes"),
                report.getString("main_sha256"), report.getString("extension_sha256"),
                report.getString("main_physical_end"), report.getString("extension_offset"),
                report.getString("extension_end"),
            )
            return AndroidWorkshopRelease(
                publicRelease, tag, manifestSha256, build, app, A7AppPin(a7Sha256(app)), pairPin,
                entry("bw16-main.bin"), entry("bw16-extension.bin"), evidence,
            ).also { it.preparePair() }
        }

        private fun JSONObject.integer(key: String): Long {
            val value = get(key)
            require(value is Int || value is Long) { "$key 不是整数" }
            return (value as Number).toLong()
        }

        private fun JSONObject.stringSet(key: String): Set<String> {
            val values = getJSONArray(key)
            return (0 until values.length()).map { values.getString(it) }.toSet().also {
                require(it.size == values.length())
            }
        }
    }
}

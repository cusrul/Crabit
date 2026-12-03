package com.example.crabit_watch_app

import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.File

class MainActivity : FlutterActivity() {
    private val updateChannel = "crabit/app_update"
    private val BW16_LOADER_REQUEST = 4102
    private var workshopUsb: WorkshopUsbChannelHandler? = null
    private var loaderPickerWaiter: ((Uri?) -> Unit)? = null

    private fun requestBw16Loader(callback: (Uri?) -> Unit) {
        if (loaderPickerWaiter != null) {
            callback(null)
            return
        }
        loaderPickerWaiter = callback
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
        }
        try {
            startActivityForResult(intent, BW16_LOADER_REQUEST)
        } catch (_: Exception) {
            loaderPickerWaiter = null
            callback(null)
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == BW16_LOADER_REQUEST) {
            val waiter = loaderPickerWaiter
            loaderPickerWaiter = null
            waiter?.invoke(if (resultCode == RESULT_OK) data?.data else null)
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        workshopUsb?.close()
        // Exactly one handler owns the channel in both build variants. Debug
        // keeps every diagnostic method; Release exposes only the explicit
        // WorkshopUsbMethods.RELEASE write path. WorkshopUsbDfu re-checks the
        // allowlist per call, so an unlisted name cannot be enabled at runtime.
        workshopUsb = WorkshopUsbDfu(
            this,
            flutterEngine.dartExecutor.binaryMessenger,
            ::requestBw16Loader,
        )
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, updateChannel)
            .setMethodCallHandler { call, result ->
                when (call.method) {
                    "version" -> result.success(versionInfo())
                    "canInstall" -> result.success(canInstall())
                    "openInstallSettings" -> {
                        openInstallSettings()
                        result.success(null)
                    }
                    "install" -> {
                        val path = call.argument<String>("path")
                        if (path.isNullOrBlank()) {
                            result.error("bad_path", "缺少 APK 路径", null)
                            return@setMethodCallHandler
                        }
                        if (!canInstall()) {
                            result.error(
                                "permission_required",
                                "请先允许 Crabit 安装未知应用",
                                null,
                            )
                            return@setMethodCallHandler
                        }
                        try {
                            installApk(File(path))
                            result.success(null)
                        } catch (error: Exception) {
                            result.error("install_failed", error.message, null)
                        }
                    }
                    else -> result.notImplemented()
                }
            }
    }

    override fun onDestroy() {
        loaderPickerWaiter?.invoke(null)
        loaderPickerWaiter = null
        workshopUsb?.close()
        workshopUsb = null
        super.onDestroy()
    }

    private fun versionInfo(): Map<String, Any> {
        val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            packageManager.getPackageInfo(packageName, android.content.pm.PackageManager.PackageInfoFlags.of(0))
        } else {
            @Suppress("DEPRECATION")
            packageManager.getPackageInfo(packageName, 0)
        }
        val code = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode.toInt()
        } else {
            @Suppress("DEPRECATION")
            info.versionCode
        }
        return mapOf(
            "versionCode" to code,
            "versionName" to (info.versionName ?: ""),
        )
    }

    private fun canInstall(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    }

    private fun openInstallSettings() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val intent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:$packageName"),
            )
            startActivity(intent)
        }
    }

    private fun installApk(file: File) {
        require(file.isFile) { "APK 不存在" }
        require(file.name.endsWith(".apk", ignoreCase = true)) { "不是 APK 文件" }
        val cache = cacheDir.canonicalFile
        require(file.canonicalFile.path.startsWith(cache.path + File.separator)) {
            "APK 必须位于应用缓存目录"
        }
        val uri = FileProvider.getUriForFile(
            this,
            "$packageName.fileprovider",
            file,
        )
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            clipData = ClipData.newRawUri("", uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        startActivity(intent)
    }
}
